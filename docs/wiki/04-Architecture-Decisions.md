# Architecture Decisions

The project records its architectural decisions as Architecture Decision Records (ADRs) in
[`docs/adr/`](https://github.com/SergeyGer/Resilient-Core-Trading/tree/main/docs/adr). Six
records cover the decisions that the acceptance case depends on. Each one states the chosen
option, the alternatives that were considered and the verification that would justify changing
the decision later.

| ADR | Decision | Status | Constrains |
| --- | --- | --- | --- |
| [0001 — Scope and numeric units](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0001-scope-and-numeric-units.md) | One EUR/USD book; integer price ticks, lots and USD cents; checked wide intermediates | Accepted (v0.1) | Every monetary and quantity calculation, the canonical hash, both fixtures |
| [0002 — ACK and fenced leadership](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0002-ack-and-fenced-leadership.md) | ACK means a committed PostgreSQL transaction; one owner row with epoch and lease; stale writers rejected at storage | Accepted (v0.1) | Commit protocol, retry semantics, failover, RPO |
| [0003 — Journal and snapshots](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0003-journal-and-snapshots.md) | Append-only journal; versioned immutable snapshots with checksum and canonical book hash; ordered replay | Accepted (v0.1) | Recovery, readiness, replay equality, evidence export |
| [0004 — Kafka and ClickHouse deduplication](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0004-kafka-and-clickhouse-deduplication.md) | At-least-once outbox with stable business IDs; `exactly_once_v2` streams; pinned connector sink with a deduplication window | Proposed (v1.0) | Publication, deduplication, quarantine, certification |
| [0005 — Post-trade limits and ML evaluation](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0005-post-trade-limits-and-ml-evaluation.md) | Crossing rule, frozen limit version, one alert per threshold, ML gating on held-out episodes | Proposed (v1.0 and v1.1) | Limit monitor, alert identity, ML01 and ML02 |
| [0006 — Offline incident investigation](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0006-offline-incident-investigation.md) | Local-only model, read-only tools, evidence-validated JSON reports, deterministic fallback | Proposed (v2.0) | Assistant runtime, report contract, AI01–AI03 |

"Accepted" means the decision is binding for the implementation in progress and may not be
changed by ordinary code review. "Proposed" means the decision is the reviewed default for a
future release; it becomes accepted when that release's gate passes.

## 0001 — Scope and numeric units

The demonstrator supports one EUR/USD book with good-till-cancelled limit orders and explicit
cancellation. Prices are integer ticks of 0.0001 USD per EUR, sizes are integer lots of 100 EUR,
and notional is integer USD cents computed as `price_ticks × quantity_lots`. Products, sums and
threshold comparisons use checked wide intermediates.

This is the decision that makes the acceptance numbers reproducible: the same integer product is
used for a fill, for a buyer's turnover increment and for a threshold comparison, so no rounding
difference can appear between the engine, the oracle and the verifier. The alternative —
decimal money or floating point — was rejected because it would make a two-implementation hash
comparison and an exact 82.5 % result depend on representation details. Multi-currency support
was rejected as out of scope for the failure model.

## 0002 — ACK and fenced leadership

A client receipt is issued only after a PostgreSQL transaction has committed on the shared
durable journal. Ownership of a book lives in one row holding the owner, a monotonically
increasing epoch, the lease expiry and the last committed sequence. Acquisition and renewal use
row locking and database time; every commit rechecks owner, epoch, lease and expected sequence
under that lock; a stale epoch is rejected at storage and the old process rejoins as a reader.

This decision converts an ambiguous client outcome into a recoverable one. If the reply is lost,
the committed receipt still exists and a retry with the same command ID returns the original
order ID and the original execution IDs. The alternative — acknowledging an in-memory or queued
write and persisting asynchronously — was rejected because it cannot promise zero lost
acknowledged commands, which is the stated recovery point objective for the single-host failure
model.

## 0003 — Journal and snapshots

The journal is append-only and authoritative. Snapshots are versioned, immutable and carry their
last sequence, a payload checksum and the canonical book hash. Recovery verifies the newest
snapshot, falls back to an earlier valid one when required, and applies the committed suffix in
order. Replay suppresses external side effects. A gap, incompatible snapshot or invalid checksum
in the only recoverable history prevents readiness and identifies the first failing sequence.

The decision separates two independent proofs: full replay and snapshot-plus-suffix must produce
identical fills and an identical final book hash. The alternative — replaying the whole journal on
every start with no snapshots — was rejected because recovery time and verification cost grow
without bound, and the alternative of treating a snapshot as the only record was rejected because
it loses the ability to prove the suffix.

## 0004 — Kafka and ClickHouse deduplication

The outbox publishes each committed event at least once with stable business identifiers. A
single active relay per book records its cursor only after broker acknowledgement, so a crash
between acknowledgement and cursor storage can repeat a publication. Kafka Streams uses
`exactly_once_v2` for its state and Kafka outputs and retains the first business digest per
execution ID for the full replay horizon: identical duplicates are counted and suppressed,
conflicting payloads are quarantined and block certification. The official ClickHouse Kafka
Connect Sink is pinned, with explicitly tested exactly-once settings, table engine and
deduplication window.

The decision is the reason a repeated delivery of F2 cannot become a third fill. It also
separates transport evidence (topic, partition, offset, attempt) from the business payload, which
is what allows the operator to show raw deliveries beside unique fills. The alternative of
claiming exactly-once delivery end to end, or of deduplicating only in ClickHouse, was rejected
because neither survives a relay restart between broker acknowledgement and cursor commit.

## 0005 — Post-trade limits and ML evaluation

The limit monitor measures gross executed buy-side notional in USD for one buyer and one
synthetic session, using the frozen limit version carried on every calculation. A threshold T is
crossed when `100 × previous < T × limit` and `100 × new ≥ T × limit`; each of 80 and 100 is
emitted once per buyer and session, in that order. An absent or invalid limit marks the
projection incomplete, emits a data-quality event and blocks the run verdict. ML gating uses
held-out episodes with frozen thresholds and separate seeds for training, calibration and
holdout.

This decision fixes the semantics of "one warning" in the acceptance case. It also prevents two
common errors: firing per fill instead of per crossing, and summing cumulative turnover
snapshots. The alternative of a pre-trade blocking limit was rejected because the specification
defines a post-trade notification policy; the alternative of evaluating the ML candidate on its
training distribution was rejected because the release gate is a generalisation claim.

## 0006 — Offline incident investigation

The v2.0 assistant runs locally, without outbound access, on a pre-staged quantized 7B–8B model
and an embedding model. It queries telemetry through a fixed read-only catalogue, produces a
JSON-first report whose every evidence item resolves to a timestamped metric, log or trace, and
renders Markdown from that JSON. When evidence is insufficient it returns `INSUFFICIENT_EVIDENCE`
with the missing signals. A deterministic summary is labelled as a fallback if inference is
unavailable.

This decision makes the assistant auditable: the report is machine-validated before it is
rendered, and the model cannot change trading state. The alternative of a hosted inference API
was rejected as a privacy and reproducibility decision, and the alternative of a free-form text
report was rejected because citations could not be verified. Local-only runtime is a project
privacy decision; the bundle preparation step may fetch public dependencies separately.

## Change only with a new ADR

An accepted ADR is a record of a decision that was made, not a description of the current code.
It is immutable with respect to its decision. When the decision must change:

1. Write a new ADR with the next number, stating the new decision, the alternatives and the
   verification that justifies it.
2. Reference the superseded ADR explicitly in the new record and mark the old record
   `Superseded by ADR-NNNN` in its status line. Do not rewrite its context or decision.
3. Update this index, and update any contract, fixture or runbook that depends on the decision
   in the same change.
4. Pass the acceptance gate that exercises the changed behaviour before the change is released.

Editorial corrections (typos, broken links, clarified wording that does not alter a decision) do
not need a new record. Changing a number does.

A new ADR is required, for example, for any of the following:

- Adding a currency, a book or an order type beyond good-till-cancelled limit orders.
- Changing a unit, a conversion, a rounding rule or the canonical serialization.
- Changing what ACK means, or moving leadership outside PostgreSQL.
- Removing snapshot verification, or changing the replay rules.
- Changing delivery guarantees, deduplication identity or the quarantine policy.
- Changing a threshold, its crossing rule, alert identity or the ML gates.
- Allowing remote inference, write-capable tools or unvalidated reports in the assistant.

The assistant indexes ADRs and runbooks locally, so an ADR that is silently edited would also
corrupt the evidence base for incident reports. The immutability rule protects the trading
record and the investigation record at the same time.

## Related documents

- [ADR directory](https://github.com/SergeyGer/Resilient-Core-Trading/tree/main/docs/adr)
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts)
- [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units)
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills)
