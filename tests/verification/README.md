# Independent verification toolkit

This directory contains the release v0.1 verification slice: an update-independent reference
oracle, a CLI verifier for the engine journal export, a synthetic export builder, the F11
negative controls and their unittest suites.

Everything is Python 3.12 standard library only. The tests and the synthetic builder run before
the Java engine exists, so CI can enforce the verifier contract from the first commit.

## Files

| File | Purpose |
| --- | --- |
| `oracle.py` | Sorted-level, FIFO-deque reference matcher, canonical book serializer/hash, turnover and threshold-alert calculator. No production code is imported. |
| `verifier.py` | CLI that reads a fixture and a journal export directory, recomputes the expected economics, compares every identity and writes `verdict.json`. |
| `synthetic.py` | Replays a fixture through the oracle and writes a valid export directory using the `journal-export-v1` layout. |
| `negative_controls.py` | F11 gate: clean + three corrupted observed datasets; prints a table and exits nonzero if any expectation is violated. |
| `test_oracle.py` | Unit tests for units, FIFO, best price, partial fills, rests, self-match, cancel, idempotency, bounds, canonical hashes, turnover and alerts. |
| `test_verifier.py` | End-to-end tests for clean runs, all three corruptions, missing evidence (BLOCKED), duplicate delivery suppression and the verdict schema. |

## Quick start

From the repository root:

```bash
# Build a synthetic export from a golden fixture (tempfile shown for example only)
python3 tests/verification/synthetic.py \
    --fixture fixtures/two_fill.json --out /tmp/rct-two-fill

# Verify it (writes /tmp/rct-two-fill/verdict.json by default)
python3 tests/verification/verifier.py \
    --fixture fixtures/two_fill.json --run /tmp/rct-two-fill

# Deliberate corruption of the observed evidence (in memory only)
python3 tests/verification/verifier.py \
    --fixture fixtures/two_fill.json --run /tmp/rct-two-fill \
    --corrupt missing_fill --out /tmp/rct-verdicts/missing-fill
```

Run the test suite and the negative-control gate:

```bash
python3 -m unittest discover -s tests/verification -p 'test_*.py' -v
python3 tests/verification/negative_controls.py
```

Neither command writes into the repository. The verifier writes `verdict.json` into `--out`
when supplied, otherwise into the run directory (or the current directory when the run
directory is absent). Synthetic runs are built in `tempfile` directories by the tests and the
negative controls.

## Exit-code contract

| Exit | Verdict | Meaning |
| --- | --- | --- |
| `0` | `PASS` | Every mandatory check passed, including receipts, identities, book hash, money and alerts. |
| `1` | `FAIL` | A populated check failed: identity, quantity, book state, hash, turnover, utilization or alert mismatch. |
| `2` | `BLOCKED` | Evidence is missing, incomplete or unreadable: missing export file, malformed JSONL, missing command receipt, missing fixture or invalid run directory. |

A FAIL anywhere wins over BLOCKED. A BLOCKED run can never be printed as PASS; CI must treat
both `1` and `2` as a failed gate for a clean run.

## Evidence consumed

The verifier reads exactly the files of `docs/contracts/journal-export-v1.md`:

| File | Use |
| --- | --- |
| `manifest.json` | Run identity, fixture identity, counts, last sequence and book hash. |
| `book_position.json` | Owner/epoch metadata and last committed sequence/hash. |
| `commands.jsonl` | One record per committed command, including canonical request and digest. |
| `receipts.jsonl` | One durable receipt per command; every client intent must resolve. |
| `events.jsonl` | `OrderAccepted`, `TradeExecuted`, `OrderCancelled`, `OrderRejected`; fills are derived from `TradeExecuted`. |
| `state.json` | Final canonical book document, byte-for-byte per `canonical-book-v1.md`. |
| `book_hash.txt` | 64 lowercase hex characters, no newline. |
| `snapshots.jsonl` | Snapshot sequence, checksum, canonical hash and order count. |
| `timings.json` | Present but not used for correctness. |

The verifier never writes into the export directory during corruption runs; corruption is
applied to a disposable in-memory copy of the loaded evidence. `test_verifier.py` additionally
asserts that all exported files are byte-identical after running all three corruption modes.

`state.json` must be exactly the canonical serialization, including no trailing newline.
`book_hash.txt` must not have a trailing newline. A BOM or whitespace in those files is a
failed formatting check, not a blocked run.

## Checks performed

| Check | Failure / block condition |
| --- | --- |
| `evidence.export_files_present` | Any required file absent or unreadable (BLOCKED). |
| `fixture.oracle_reconciliation` | The fixture's declared expected output disagrees with the independent oracle. |
| `evidence.identity` | `manifest.book_id`, `session_id`, `fixture_id` or schema version mismatch. |
| `evidence.counts` | Manifest counts disagree with the files; fewer records than declared is BLOCKED. |
| `receipts.reconciliation` | Every command has one receipt with a recognized `ACCEPTED`, `REJECTED`, `DUPLICATE` or `CONFLICT` outcome; execution IDs and executed lots agree with the fills. Missing receipts are BLOCKED. |
| `receipts.request_digest` | Recomputed canonical request digest differs from the command or receipt. |
| `executions.format_and_consistency` | Execution ID is not `session/command_seq/fill_ordinal`, ordinals are not contiguous, a maker order is missing, or a counterparty does not own its order. |
| `executions.match_expected` | Any execution identity, seller, buyer, price or quantity differs from the fixture. |
| `book.state` | Any order field, status, sequence or order set differs from the fixture. |
| `book.invariant` | `original != executed + cancelled + open`, a negative quantity, or a status inconsistent with the quantities. |
| `book.executions_reconcile` | The executed lots in `state.json` do not equal the sum of the canonical executions for that order. |
| `book.canonical_hash` | Canonical text differs from the serialization rules or its SHA-256 differs from the fixture expectation. |
| `book.hash_evidence` | `book_hash.txt`, `manifest.book_hash`, `book_position.last_book_hash`, sequence metadata or a final-sequence snapshot disagree. |
| `turnover.buyer_turnover` | Observed buyer turnover differs in USD cents. |
| `turnover.utilization` | `floor(turnover * 10000 / limit)` differs. |
| `alerts.expected_and_counts` | An alert identity, trigger execution, trigger sequence, threshold count or ordering differs. |
| `resting.remainders` | Per-account open lots differ. |
| `receipts.buy_order_identity` | The fixture's buy command resolves to another order ID, or has no receipt (BLOCKED). |
| `negative_control.injection_applied` | Only present with `--corrupt`; the requested injection could not be applied. |

`verdict.json` also contains `canonical_executions[]`, a `turnover` object with observed,
expected and delta values, an `alerts` object with observed/expected lists and counts,
`source_positions.observed`/`expected`, every `client_intents` resolution and
`first_mismatching_identifier`. With `--corrupt`, it carries `corrupted_with` (and a
human-readable `corruption_detail`).

## Independent oracle rules

* One `(book_id, session_id)` stream. Price ticks and lots are positive integers; notional in
  USD cents is `price_ticks * quantity_lots`; the product is range-checked as a wide integer.
* Each side keeps a sorted list of price levels and a `collections.deque` per level. Matching
  selects the best price, then the oldest resting order at that price, and executes at the
  resting order's price. A partial fill keeps priority. An unfilled incoming remainder rests
  at its limit with its original sequence.
* If the next eligible maker is owned by the incoming account, the incoming remainder is
  cancelled with `SELF_MATCH`; earlier third-party fills stand and the resting order keeps its
  queue position.
* Only the owner can cancel. Unknown order, wrong owner and terminal order produce committed
  business rejections with stable reasons. A retransmitted identical cancel returns
  `DUPLICATE`.
* Idempotency is keyed by `(client_id, command_id)`. An identical canonical request returns the
  stored receipt as `DUPLICATE` with the original execution IDs; a changed payload returns
  `CONFLICT` with `IDEMPOTENCY_CONFLICT` and changes no book state.
* Statuses are `OPEN`, `PARTIALLY_FILLED`, `FILLED`, `CANCELLED`; every accepted order
  satisfies `quantity = executed + cancelled + remaining`.
* Order ID is `session/sequence`; execution ID is `session/command_sequence/fill_ordinal`;
  event ID is `session/command_sequence/event_index`.
* The canonical book document is emitted with the exact field order and minimal JSON escaping
  from `docs/contracts/canonical-book-v1.md`; its SHA-256 is the book hash.
* Buyer turnover sums `price_ticks * quantity_lots` over unique buy-side executions. Sells and
  cancellations do not change it. Utilization is `floor(turnover * 10000 / limit)`.
* Threshold `T` is crossed when `100 * previous < T * limit <= 100 * new`. Thresholds 80 then
  100 are emitted once per buyer/session, carrying `limit_version`, the triggering execution
  ID and command sequence.

## Negative controls and F11

`negative_controls.py` builds one valid two-fill synthetic export, then runs:

| Control | Injection | Required observation |
| --- | --- | --- |
| `clean` | None | exit `0`, verdict `PASS`, observed turnover `6,600,000` cents. |
| `missing_fill` | Drop the second `TradeExecuted` event | exit `1`, observed turnover `3,300,000` cents, first mismatch `fx1/3/2`. |
| `double_count` | Repeat F2's monetary contribution as a new execution identity `fx1/3/3` | exit `1`, observed turnover `9,900,000` cents, first mismatch `fx1/3/3`; a 100% alert appears. |
| `swap_sellers` | Swap seller identities, aggregate unchanged | exit `1`, observed turnover still `6,600,000` cents; failure is on `.seller` identity, not money. |

The double-count injection deliberately uses a fresh execution identity: an identical repeated
delivery with the same `execution_id` is legitimate at-least-once delivery and must be
suppressed by canonical deduplication (the verifier does that, and a test covers it). A broken
projection that counts the same money without a new identity is represented by a repeated
contribution with a distinct identity; the verifier catches it in execution identity, receipt
reconciliation, book reconciliation and turnover.

The script exits `0` only when all four expectations hold and the run directory is unchanged
after the controls. Any accepted corruption, wrong observed turnover or leaked disk mutation
makes it exit `1`, which is the CI gate required by the specification's "deliberately failing
verification fixture".

## Canonical expected book hashes

Computed from the fixture `expected.book.orders`, sorted by sequence, with
`last_sequence = max(command_seq)` and the exact canonical serialization. These values are not
written into `fixtures/` by this change because `fixtures/` is outside the verification write
scope; they are the suggested `expected.book_hash` additions.

| Fixture | SHA-256 of canonical book document |
| --- | --- |
| `fixtures/two_fill.json` | `6a073a87de5ac4c042e0858b45109fc73a02b1d393c23d243805b45a47dc1326` |
| `fixtures/one_fill.json` | `d4877f4e9ba030dbabde8ea842093c3a21978b26230f10b2039c90d1ba80fd21` |

Suggested additions (for the owner of `fixtures/`):

```json
"expected": {
  "last_sequence": 3,
  "book_hash": "6a073a87de5ac4c042e0858b45109fc73a02b1d393c23d243805b45a47dc1326"
}
```

```json
"expected": {
  "last_sequence": 2,
  "book_hash": "d4877f4e9ba030dbabde8ea842093c3a21978b26230f10b2039c90d1ba80fd21"
}
```

Canonical `state.json` text for the two-fill fixture:

```json
{"book_id":"EURUSD","session_id":"fx1","last_sequence":3,"orders":[{"order_id":"fx1/1","account":"S1","side":"SELL","price_ticks":11000,"quantity_lots":300,"executed_lots":300,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":1},{"order_id":"fx1/2","account":"S2","side":"SELL","price_ticks":11000,"quantity_lots":700,"executed_lots":300,"cancelled_lots":0,"remaining_lots":400,"status":"PARTIALLY_FILLED","sequence":2},{"order_id":"fx1/3","account":"B","side":"BUY","price_ticks":11000,"quantity_lots":600,"executed_lots":600,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":3}]}
```

Canonical `state.json` text for the one-fill fixture:

```json
{"book_id":"EURUSD","session_id":"fx2","last_sequence":2,"orders":[{"order_id":"fx2/1","account":"S","side":"SELL","price_ticks":11000,"quantity_lots":1000,"executed_lots":600,"cancelled_lots":0,"remaining_lots":400,"status":"PARTIALLY_FILLED","sequence":1},{"order_id":"fx2/2","account":"B","side":"BUY","price_ticks":11000,"quantity_lots":600,"executed_lots":600,"cancelled_lots":0,"remaining_lots":0,"status":"FILLED","sequence":2}]}
```

## Assumptions and ambiguities

These are the decisions the verifier implements where the specification or contracts leave room.
They are listed so the Lead can promote them into the contracts or fixtures.

1. **Account equals client ID.** The fixtures have no separate account field. `client_id` is
   used as the order owner/account in `OrderAccepted`, fills and the canonical book.
2. **Limit version.** Fixtures do not declare a limit version; the verifier and oracle use
   `limit_version = 1`. If a fixture adds `reference_data.limit_version`, this should be read
   from it.
3. **Self-match receipt.** A self-matched placement is `ACCEPTED` with `reason = SELF_MATCH`,
   the executed lots, `cancelled_lots` for the cancelled remainder and `remaining_lots = 0`.
   The journal contract does not spell out whether self-match is `ACCEPTED` or `REJECTED`; the
   quantity invariant requires the order to be accepted.
4. **Owner-cancel event reason.** An owner cancellation emits `OrderCancelled` with
   `reason = "CANCELLED"`. The contract lists stable *rejection* reasons only and does not name
   a success reason.
5. **Canonical request.** The digest covers `operation`, `book_id`, `session_id` and the
   operation payload (`side`, `price_ticks`, `quantity_lots` for PlaceLimit; `order_id` for
   CancelOrder). `client_id` and `command_id` are the idempotency key, not payload.
6. **Receipt fields.** Placement receipts include an additive `cancelled_lots` field (0 except
   for self-match) so the cancelled remainder is visible without a `GetOrder` call.
7. **Duplicate retries consume a command sequence.** A retransmission is a processed command
   with its own receipt row and sequence; its receipt content is the original receipt up to
   `command_seq` and `outcome`.
8. **Fixture fills enumerate all executions.** `expected.fills` is treated as the complete list
   of canonical executions for the run, not just the buy order's. Both current fixtures satisfy
   this.
9. **Last sequence.** The canonical `last_sequence` is the last committed command sequence,
   including duplicate/conflicting commands. The fixtures do not currently declare it; the
   verifier falls back to the maximum fixture command sequence and suggests adding it.
10. **Open-lot field naming.** `one_fill.json` declares `expected.book.s_open_lots`, while
    `two_fill.json` declares `s1_open_lots` and `s2_open_lots`. The verifier derives per-account
    open lots from `expected.book.orders` and accepts any `<account>_open_lots` key, so both
    files work; a single documented schema would be clearer.
11. **No analytics artifact in the export contract.** Turnover and alerts are recomputed from
    committed `TradeExecuted` events, not read from a ClickHouse projection. This is why the
    double-count control injects a repeated contribution into the observed event evidence
    rather than editing a turnover file.
12. **Snapshots.** The synthetic builder snapshots after every committed command; the verifier
    validates snapshot structure and only compares the hash to the final book when the latest
    snapshot is at the final sequence. The `journal-export-v1` manifest example's counts are
    illustrative and are not treated as a required engine policy.
13. **Missing receipts are BLOCKED.** A command without a receipt is incomplete evidence, not
    a proved economic mismatch. A receipt with an unrecognized outcome or mismatched executed
    lots is a FAIL.
14. **Spec unit prose.** Section 01 writes the limit as "80,000" (USD) while fixtures use
    `buyer_limit_usd_cents = 8000000`. The verifier works strictly in cents.
15. **`book_position.json` key names.** The contract describes "last committed sequence" and
    "last book hash" but does not fix the JSON keys. The verifier accepts `last_sequence` or
    `last_committed_sequence`, and `last_book_hash` or `book_hash`, then normalizes them.

## CI wiring for the Lead

Add both commands as required steps of the verification job; no `pip install` is needed:

```bash
python3 -m unittest discover -s tests/verification -p 'test_*.py' -v
python3 tests/verification/negative_controls.py
```

The second command is the "deliberately failing verification fixture" gate: it must exit `0`
because the clean control passes and all three corruptions fail. It is not expected to fail the
build; a *corrupted* run is run by the script internally and its nonzero exit is asserted. The
script exits `1` if the verifier accepts a corruption, reports the wrong observed turnover, or
mutates the run directory.
