# Canonical book document v1

The canonical book document is the deterministic serialization of the accepted order book at a
committed sequence. Its SHA-256 is the canonical book hash compared by the engine, the Java
test oracle, the independent Python oracle and the verifier. All implementations must produce
byte-identical text for the same logical state.

## Serialization rules

1. UTF-8 text without a byte-order mark, LF line endings, no trailing whitespace, no trailing
   newline inside the hashed payload.
2. Object keys in the order listed below; no extra keys.
3. No whitespace between tokens: `{"key":value,...}`.
4. Integers as decimal JSON numbers without plus signs or leading zeros.
5. Strings use minimal JSON escaping: only `"`, `\`, and control characters below `0x20` are
   escaped (`\"`, `\\`, `\n`, `\r`, `\t`, `\u00XX` with lowercase hex). All domain identifiers
   in this project are ASCII, so in practice no escaping occurs.
6. Arrays preserve the declared order. The `orders` array is sorted by `sequence` ascending.
7. `null` is never emitted; omit a nullable field only as declared below.

## Document

```json
{"book_id":"EURUSD","session_id":"fx1","last_sequence":3,"orders":[{"order_id":"fx1/1","account":"S1","side":"SELL","price_ticks":11000,"quantity_lots":300,"executed_lots":300,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":1}]}
```

| Field | Rule |
| --- | --- |
| `book_id` | Accepted book identifier |
| `session_id` | Accepted session identifier; `(book_id, session_id)` names the stream |
| `last_sequence` | Last committed command sequence of the session |
| `orders[].order_id` | `session_id + "/" + sequence` |
| `orders[].account` | Owning account |
| `orders[].side` | `BUY` or `SELL` |
| `orders[].price_ticks` | Integer USD ticks, `1 tick = 0.0001 USD per EUR` |
| `orders[].quantity_lots` | Original integer lots, `1 lot = 100 EUR` |
| `orders[].executed_lots` | Executed lots |
| `orders[].cancelled_lots` | Cancelled lots |
| `orders[].remaining_lots` | `quantity_lots - executed_lots - cancelled_lots` |
| `orders[].status` | `OPEN`, `PARTIALLY_FILLED`, `FILLED` or `CANCELLED` |
| `orders[].sequence` | Committed arrival sequence of the placing command; FIFO tie-break |

Rejected placements produce no order entry. Cancelled orders remain in the document with their
prior fills.

## Hash

`book_hash = sha256(utf8(canonical_document))` rendered as 64 lowercase hex characters.

## Versioning

Changing a serialization rule, a field name or the sort order requires a new document version
(`canonical-book-v2`), a compatibility fixture and an ADR. A hash mismatch between independent
implementations is an integrity failure and blocks certification.
