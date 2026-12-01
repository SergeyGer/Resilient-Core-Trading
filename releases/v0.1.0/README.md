# v0.1.0 — Core

The first usable slice: one EUR/USD book, a durable PostgreSQL journal, exact replay from a
versioned snapshot plus the committed suffix, an independent verification path and a minimal
read-only operator view.

## What is in this release

- Domain contract: integer price ticks (0.0001 USD per EUR), integer lots (100 EUR), USD cents
  as `price_ticks * quantity_lots`, checked wide intermediates, order states and the quantity
  invariant.
- Pure matching library: best price then oldest resting order, execution at the resting price,
  partial fills that keep their queue position, self-match cancellation of the incoming
  remainder, owner-only cancel and terminal-order rejection.
- Durable journal: one PostgreSQL transaction per command with owner/epoch/lease fencing,
  contiguous command sequences, stable order and execution identifiers, stored receipts and a
  canonical request digest on `(client_id, command_id)`.
- Versioned immutable snapshots with payload checksum and canonical book hash; replay accepts a
  valid snapshot plus suffix and blocks readiness on a sequence or event-index gap, naming the
  first failing sequence.
- Command-line receipts for place, cancel, command lookup, order lookup, fixture scripting,
  export, replay, snapshot, seeding and explicit namespace reset.
- Test-only fault barriers at `before_commit` and `after_commit_before_reply` boundaries.
- Independent Java reference matcher (test oracle) compared against production matching after
  every command on seeded generated workloads.
- Independent Python verifier that recomputes fills, counterparties, money, utilization and
  alerts, validates the canonical book hash and reconciles every client intent; negative controls
  prove that a removed fill, a double-counted fill and swapped sellers each fail a run.
- Minimal read-only operator view showing the pinned context, order book, unique fills, journal
  receipts and the buyer limit projection on one screen.
- Golden fixtures: the two-fill acceptance trade and the one-fill regression, including expected
  execution identities and canonical book hashes.

## Acceptance evidence

| Gate | Result |
| --- | --- |
| Two-fill fixture in memory (independent oracle) | PASS |
| One-fill regression in memory (independent oracle) | PASS |
| Two-fill fixture from durable storage + independent verifier | PASS |
| One-fill regression from durable storage + independent verifier | PASS |
| F01 same-price FIFO, partial fill, cancel, replay with and without snapshot | PASS |
| F02 stop before commit, retry, one receipt and single logical executions | PASS |
| F04 concurrent identical commands converge; changed payload conflicts without state change | PASS |
| F10 damaged newest snapshot falls back; event gap blocks readiness at the first failing sequence | PASS |
| F11 missing fill, double count and swapped sellers each fail the verifier | PASS |

The exported evidence directory carries the machine-readable matrix result, the verifier
verdicts and the canonical book hashes. See `manifest.json` in this directory for the recorded
identities and checksums.

## Reproduction

```bash
make up-core
make demo
make verify
make chaos-test
```

`make demo` prints the evidence directory and the verdict. `make verify` re-runs the independent
verifier against the latest run or an explicit `RUN_ID`.

## Known limitations in this slice

- One engine process writes at a time; the warm-standby promotion path, client/gateway gRPC
  surface and lost-reply recovery arrive in v0.2.
- The operator view is read-only and fixture-driven; console controls arrive with v1.0.
- Kafka, Avro, ClickHouse and the post-trade limit monitor are v1.0 scope; v0.1 computes and
  verifies turnover and alerts in process to lock the monetary rules.
- Performance targets are not yet measured; the reference host declaration and benchmark
  protocol are v1.0 gates.
- Licence remains provisional (Apache-2.0) until the owner confirms it in a release manifest.
