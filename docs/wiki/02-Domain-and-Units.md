# Domain and Units

The domain is intentionally narrow: one EUR/USD book, good-till-cancelled limit orders and
explicit cancellation. The narrowness is what makes the acceptance case provable — every
quantity and every amount can be recomputed by hand and by an independent implementation.

## Stream namespace

The trading session and the book identifier form an immutable stream namespace. The pair
`(book_id, session_id)` names the stream, owns the command sequence and prefixes every business
identifier:

| Identifier | Derivation | Example |
| --- | --- | --- |
| Order ID | `session_id + "/" + command_seq` | `fx1/3` |
| Execution ID | `session_id + "/" + command_seq + "/" + fill_ordinal` | `fx1/3/2` |
| Event ID | `session_id + "/" + command_seq + "/" + event_index` | `fx1/3/4` |

Execution identities are derived, not generated randomly, so a replay reconstructs them exactly
and a leader change cannot renumber a fill. A new release dataset keeps the same namespace
prefix when it reproduces the same fixture; a new session is a new key with its own sequence and
its own turnover.

## Units

| Quantity | Unit | Representation | Conversion |
| --- | --- | --- | --- |
| Price | 0.0001 USD per EUR (one tick) | Integer `price_ticks` | 1.1000 USD/EUR = 11,000 ticks |
| Size | 100 EUR (one lot) | Integer `quantity_lots` | 60,000 EUR = 600 lots |
| Notional | USD cents | Integer `usd_cents` | `price_ticks × quantity_lots` |

The notional formula is exact rather than approximate. One lot at one tick is
0.0001 USD × 100 EUR = 0.01 USD = one cent, so multiplying ticks by lots yields cents directly,
with no division and no rounding. Two consequences follow:

- The same integer product is used for a fill, for a turnover increment and for a threshold
  comparison. There is one monetary formula in the system, not three.
- Any product, sum or threshold comparison that can leave the 32-bit range is computed with
  checked wide intermediates. Overflow is a rejected input, never a wrapped value.

Worked example from the acceptance trade: 11,000 ticks × 300 lots = 3,300,000 cents = USD 33,000
per fill. Two fills give 6,600,000 cents = USD 66,000.

Prices and quantities are positive integral values. Off-grid wire values, non-positive values
and out-of-range amounts are rejected before the book is touched; notional is never computed
from a floating-point value, and no amount is ever stored as a decimal string.

## Matching rules

| Rule | Binding behaviour |
| --- | --- |
| Crossing | A buy can execute at or below its limit; a sell at or above it. |
| Selection | Best available price first, then the oldest resting order at that price. |
| Execution price | The resting order's price, not the incoming order's limit. |
| FIFO | Committed arrival sequence breaks ties. |
| Partial fill | A partial fill retains the resting order's priority. |
| Incoming remainder | Any unfilled incoming balance rests at its limit with its original sequence. |
| Self-match | If the next eligible maker belongs to the incoming account, cancel the incoming remainder with `SELF_MATCH`. Earlier third-party fills stand and the resting order keeps its position. |
| Cancellation | Only the owner can cancel an open remainder. A new cancel on a filled or cancelled order returns a recorded business rejection. A retransmitted cancel returns its original receipt. |
| Bounds | Accept positive integral ticks and lots; reject off-grid and out-of-range values. |

Self-match deserves emphasis: it is not a rejection of the whole command. Fills that already
executed against third parties remain valid and keep their execution IDs; only the remainder
that would have traded against the same account is cancelled, and the reason `SELF_MATCH` is
recorded on the cancellation event.

## Order states and the quantity invariant

Accepted orders are in exactly one of four states:

| State | Meaning |
| --- | --- |
| `OPEN` | Accepted, nothing executed and nothing cancelled |
| `PARTIALLY_FILLED` | Some quantity executed, remainder still open and cancellable |
| `FILLED` | Original quantity fully executed |
| `CANCELLED` | Remainder cancelled; prior fills are preserved |

For every accepted order:

```text
quantity_lots = executed_lots + cancelled_lots + remaining_lots
```

A rejected placement produces no book entry at all. Cancelled orders remain in the book
document with their prior fills, and a fill always has two distinct order IDs, one agreed price
and one agreed quantity. These are equality checks, not conventions: the oracle and the verifier
assert them after every command.

## Commands and receipts

The client-facing contract has four operations. All are idempotent by `(client_id, command_id)`,
where the command ID is generated and persisted by the client before the first send and its
scope is the authenticated client across all retained sessions.

| Operation | Request | Contract |
| --- | --- | --- |
| `PlaceLimit` | `command_id`, `session_id`, `symbol`, `side`, `price_ticks`, `quantity_lots` | Durable receipt with order ID, outcome, command sequence, executed and remaining lots, and ordered execution IDs |
| `CancelOrder` | New `command_id`, `session_id`, original `order_id` | Cancelled lots or a stable rejection reason; prior fills preserved |
| `GetCommand` | Authenticated client and `command_id` | Read committed storage; return the original receipt |
| `GetOrder` | Authenticated client and `order_id` | Latest committed status and quantities, which may advance after the placement receipt |

Same key and same canonical payload returns the stored receipt, including the original execution
IDs. A changed payload is a business conflict: `ALREADY_EXISTS` with `IDEMPOTENCY_CONFLICT`, and
no state change. The canonical digest covers validated domain fields, including operation and
session, and excludes retry count, timestamps and tracing headers. The binding is retained for
the full history of the release dataset, including completed, cancelled and business-rejected
commands.

## Canonical book document and hash

The canonical book document is the deterministic serialization of the accepted book at a
committed sequence. Its SHA-256 is the canonical book hash compared by the engine, the Java test
oracle, the independent Python oracle and the verifier. For the two-fill fixture the final
document is:

```json
{"book_id":"EURUSD","session_id":"fx1","last_sequence":3,"orders":[{"order_id":"fx1/1","account":"S1","side":"SELL","price_ticks":11000,"quantity_lots":300,"executed_lots":300,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":1},{"order_id":"fx1/2","account":"S2","side":"SELL","price_ticks":11000,"quantity_lots":700,"executed_lots":300,"cancelled_lots":0,"remaining_lots":400,"status":"PARTIALLY_FILLED","sequence":2},{"order_id":"fx1/3","account":"B","side":"BUY","price_ticks":11000,"quantity_lots":600,"executed_lots":600,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":3}]}
```

The serialization rules are part of the contract, not an implementation detail: UTF-8 without a
byte-order mark, LF line endings, no trailing whitespace and no trailing newline in the hashed
payload; keys in the declared order and no extra keys; no whitespace between tokens; integers in
plain decimal; minimal JSON escaping; the `orders` array sorted by `sequence` ascending; and no
`null` values. Any independent implementation that follows the rules must produce byte-identical
text for the same logical state. The full rules and field semantics are in the
[canonical book document v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/canonical-book-v1.md).

Because the hash is compared across implementations, a mismatch is an integrity failure and
blocks certification. Changing a serialization rule, a field name or the sort order requires a
new document version, a compatibility fixture and an architecture decision record.

## Fixtures and expected numbers

Both fixtures are golden inputs with golden outputs, committed before the production matching
path exists. They pin identity as well as money.

| Property | Two-fill acceptance case | One-fill regression |
| --- | --- | --- |
| Fixture | `fixtures/two-fill.json` | `fixtures/one-fill.json` |
| Session | `fx1` | `fx2` |
| Commands | Sell 300 lots (S1), sell 700 lots (S2), buy 600 lots (B) | Sell 1,000 lots (S), buy 600 lots (B) |
| Command sequence of the buy | 3 | 2 |
| Buyer order | `fx1/3` | `fx2/2` |
| Fills | `fx1/3/1` from S1, `fx1/3/2` from S2, 300 lots each | `fx2/2/1` from S, 600 lots |
| Resting remainder | S2 keeps 400 lots (40,000 EUR) | S keeps 400 lots (40,000 EUR) |
| Buyer turnover | 6,600,000 cents = USD 66,000 | 6,600,000 cents = USD 66,000 |
| Buyer limit | 8,000,000 cents = USD 80,000 | 8,000,000 cents = USD 80,000 |
| Utilization | 8,250 bps = 82.5 % | 8,250 bps = 82.5 % |
| 80 % alerts | 1, triggered by `fx1/3/2` | 1, triggered by `fx2/2/1` |
| 100 % alerts | 0 | 0 |

The fixture files also carry the expected final book, order by order, including executed,
cancelled and remaining lots and the status of each order. Comparing the fill identities as well
as the money is mandatory: a scenario in which the sellers are swapped can still sum to
USD 66,000 and must fail.

### The threshold arithmetic

Turnover after F1 is 3,300,000 cents; after F2 it is 6,600,000 cents. For threshold T the
crossing rule is:

```text
100 × previous_turnover < T × limit   and   100 × new_turnover ≥ T × limit
```

At T = 80 with a limit of 8,000,000 cents: 100 × 3,300,000 = 330,000,000 < 640,000,000, so the
80 % threshold is not crossed by F1; 100 × 6,600,000 = 660,000,000 ≥ 640,000,000, so it is
crossed by F2 and fires exactly once. At T = 100 the comparison is against 800,000,000 and
660,000,000 never reaches it, so there is no 100 % alert. The multiplication by 100 is the reason
threshold comparisons use wide intermediates: a large limit multiplied by a percentage exceeds
32-bit range long before the turnover does.

Utilization is 6,600,000 × 10,000 / 8,000,000 = 8,250 basis points, reported as 82.5 %.

### What the fixtures forbid

- A financial calculation in floating point. The expected values are integers in cents and
  basis points.
- Summing cumulative turnover snapshots. Published turnover is derived from unique executions or
  taken as the latest cumulative value by sequence; summing snapshots would double-count.
- Treating a repeated delivery as a new fill. Duplicate deliveries are counted separately as raw
  deliveries and suppressed for business purposes.
- Keeping a fill after a retry as a second execution. The receipt returns the original execution
  IDs, in order.

## Related documents

- [Journal export contract v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/journal-export-v1.md) — receipts, events and book position as exported for verification.
- [Two-fill fixture](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/fixtures/two-fill.json) and [one-fill fixture](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/fixtures/one-fill.json).
- [ADR 0001 — scope and numeric units](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0001-scope-and-numeric-units.md).
- [ADR 0005 — post-trade limits and ML evaluation](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0005-post-trade-limits-and-ml-evaluation.md).
